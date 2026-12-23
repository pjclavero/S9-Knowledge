"""B02.4, revisión independiente de a4471f5b: una prueba por defecto corregido. Nombres inventados."""
from __future__ import annotations

import random

from fabricas import GeneradorFalso, VerificadorFalso, ejecutar, fragmento, respuesta_le, resultado
from test_motor import sin_violaciones

F = "+ hecho narrador"
A, B = "Aldo Ferro", "Bruno Sala"


def P(t):
    return ("entidad", t, {"tipo": "persona"})


def L(t):
    return ("entidad", t, {"tipo": "lugar"})


def _uno(texto, e, r, ver=None, **k):
    ch = fragmento(texto)
    lote = ejecutar([ch], GeneradorFalso(e, r), ver or VerificadorFalso(), **k)
    sin_violaciones(lote, ch)
    return lote


# ------------------------------------------------------------------ A1
def test_a1_un_elemento_malo_no_tumba_el_lote_y_el_id_distingue_tiempo_y_hablante():
    # Dos tiempos de la misma frase: dos afirmaciones con id distinto (antes, ID_DUPLICADO y lote perdido).
    lote = _uno("Aldo Ferro atacó Torre Alta en 1150 y en 1160.", [P(A), L("Torre Alta")],
                [("afirmacion", "atacó", {"s": A, "o": "Torre Alta", "t": t, "tp": "exacta", "ti": t, "f": F})
                 for t in ("1150", "1160")])
    assert sorted(c.valid_time.start for c in lote.claims) == ["1150", "1160"]
    assert len({c.claim_id for c in lote.claims}) == 2
    # Dos hablantes de la misma frase, y un rumor con hablante (el contrato lo rechaza): solo este se pierde.
    t = "Según Lía Brun y según Juan Paz, Aldo Ferro sirvió a Bruno Sala."
    r = [("afirmacion", "sirvió a", {"s": A, "o": B, "h": h, "vh": "según", "f": "+ hecho fuente"})
         for h in ("Lía Brun", "Juan Paz")]
    r.append(("afirmacion", "sirvió a", {"s": A, "o": B, "h": "Lía Brun", "vh": "según", "f": "+ hecho rumor"}))
    lote = _uno(t, [P(A), P(B), P("Lía Brun"), P("Juan Paz")], r)
    assert sorted(c.attribution.speaker_text for c in lote.claims) == ["Juan Paz", "Lía Brun"]
    assert [i.code for i in lote.issues].count("elemento_malformado") == 1


def test_a1_respuestas_malformadas_aleatorias_siempre_dan_lote():
    """Respuestas con formas y valores imposibles (semillas fijas): siempre sale un lote válido."""
    nombres = [A, B, "Torre Alta", "Lía Brun"]
    valores = [None, 5, 1.5, True, "", [], [None, 3], {"x": 1}, "1204-13-45", "12.000", "x" * 300]
    for sem in range(60):
        R = random.Random(sem)
        texto = f"{A} sirvió a {B} en Torre Alta en 1150 según Lía Brun."
        ex = [P(A), P(B), L("Torre Alta")]
        for _ in range(R.randint(1, 4)):
            at = {"s": R.choice(nombres + valores), "o": R.choice(nombres + valores),
                  "f": R.choice([F, "+ hecho rumor", "+ hecho personaje", "+ hecho fuente", "? x", None, 3]),
                  "t": R.choice(["1150", "1204-13-45", None, 7]), "tp": R.choice(["exacta", "rara", None]),
                  "ti": R.choice(["1150", "1204-13-45", "-x", None, 3]), "tc": R.choice(["gregoriano", None]),
                  "h": R.choice(["Lía Brun", None, 4, ["Lía Brun", B]]), "vh": "según",
                  "v": R.choice(valores), "tv": R.choice(["numero", "cantidad", "fecha", None, 9]),
                  "u": R.choice(["naves", None, 2]), "p": R.choice(["sirvió a", None, 8, ""]),
                  "part": R.choice(valores + [[A, B + "|jefe"]]), "lugar": R.choice(nombres + valores),
                  "cond": R.choice(valores + [A])}
            at = {k: v for k, v in at.items() if R.random() < .7}
            ex.append((R.choice(["afirmacion", "evento", "regla", "alias", "entidad"]),
                       R.choice(["sirvió a", "", "nada"]), at))
        ch = fragmento(texto)
        lote = ejecutar([ch], GeneradorFalso(lambda q, x=ex: resultado(respuesta_le(x))),
                        VerificadorFalso(identidad=lambda e: "misma"))
        sin_violaciones(lote, ch)
        assert ch.chunk_id in lote.chunk_ids_processed, sem


# ------------------------------------------------------------------ A2
def test_a2_nombrado_no_es_alias_y_un_alias_rechazado_no_queda_unido():
    lote = _uno("Aldo Ferro fue nombrado capitán de la Liga Austral.",
                [P(A), ("entidad", "Liga Austral", {"tipo": "organización"})],
                [("afirmacion", "nombrado capitán de", {"s": A, "o": "Liga Austral", "f": F})])
    assert all(not e.aliases for e in lote.entities)
    assert [c.predicate.label_es for c in lote.claims] == ["nombrado capitán de"]
    # Denominación completa: es alias, pero se verifica aparte; si el verificador no lo sostiene, se retira
    # y la entidad sigue publicada.
    t = "Aldo Ferro, conocido como el Halcón Rojo, llegó a Torre Alta."
    r = [("afirmacion", "conocido como el Halcón Rojo", {"s": A, "o": "el Halcón Rojo", "f": F})]
    lote = _uno(t, [P(A), L("Torre Alta")], r,
                VerificadorFalso(lambda e: "no_sustenta" if "también se llama" in e["proposicion"] else "sustenta"))
    aldo = next(e for e in lote.entities if e.preferred_label == A)
    assert aldo.aliases == [] and aldo.decision.auto_accepted
    lote = _uno(t, [P(A), L("Torre Alta")], r)
    aldo = next(e for e in lote.entities if e.preferred_label == A)
    assert [a.text for a in aldo.aliases] == ["el Halcón Rojo"] and aldo.decision.auto_accepted


# ------------------------------------------------------------------ A3
def _varios(textos, resp, ver, **k):
    chs, ini = [], 0
    for i, t in enumerate(textos):
        chs.append(fragmento(t, seq=i, inicio=ini))
        ini += len(t) + 1

    def g(req):
        for t, r in zip(textos, resp):
            if t in req.prompt:
                return resultado(respuesta_le(r))
        raise AssertionError("petición inesperada")
    lote = ejecutar(chs, GeneradorFalso(g), ver, **k)
    sin_violaciones(lote, *chs)
    return lote, chs


def test_a3_tipos_abiertos_distintos_no_vetan_una_identidad_confirmada():
    T = ["Aldo Ferro sirvió a Bruno Sala.", "Aldo Ferro atacó Torre Alta."]
    for tipo, unidas in (("caballero", True), ("lugar", False)):
        R = [[P(A), P(B), ("afirmacion", "sirvió a", {"s": A, "o": B, "f": F})],
             [("entidad", A, {"tipo": tipo}), L("Torre Alta"), ("afirmacion", "atacó", {"s": A, "o": "Torre Alta", "f": F})]]
        lote, _ = _varios(T, R, VerificadorFalso(identidad=lambda e: "misma"))
        aldos = [e for e in lote.entities if e.preferred_label == A]
        assert (len(aldos) == 1 and aldos[0].decision.auto_accepted) is unidas, tipo
        assert all(c.decision.auto_accepted for c in lote.claims) is unidas, tipo


# ------------------------------------------------------------------ A4
class _FallaSoporte(VerificadorFalso):
    """La verificación de soporte del fragmento con «visitó» falla (tiempo agotado); el resto responde."""

    def generate(self, req):
        if "identidad" not in (req.system or "") and "visitó" in req.prompt:
            raise TimeoutError()
        return super().generate(req)


def test_a4_un_fallo_de_verificacion_en_un_fragmento_no_inutiliza_los_sanos():
    T = ["Aldo Ferro sirvió a Bruno Sala.", "Aldo Ferro atacó Torre Alta.", "Aldo Ferro visitó Puerto Gris."]
    R = [[P(A), P(B), ("afirmacion", "sirvió a", {"s": A, "o": B, "f": F})],
         [P(A), L("Torre Alta"), ("afirmacion", "atacó", {"s": A, "o": "Torre Alta", "f": F})],
         [P(A), L("Puerto Gris"), ("afirmacion", "visitó", {"s": A, "o": "Puerto Gris", "f": F})]]
    lote, chs = _varios(T, R, _FallaSoporte(identidad=lambda e: "misma"))
    assert lote.chunk_ids_pending == [chs[2].chunk_id] and lote.chunk_ids_processed == [chs[0].chunk_id, chs[1].chunk_id]
    aldo = [e for e in lote.entities if e.preferred_label == A]
    assert len(aldo) == 1 and aldo[0].decision.auto_accepted
    assert sorted(c.predicate.label_es for c in lote.claims if c.decision.auto_accepted) == ["atacó", "sirvió a"]


# ------------------------------------------------------------------ A5
def test_a5_una_disyuncion_no_se_acepta_por_regla():
    from fabricas import documento_stanza
    C = "Carlos Vega"
    for t, s, o in ((f"{A} o {B} mató a {C}.", A, C), (f"{C} mató a {A} o {B}.", C, A), (f"{A} mató a {C}.", A, C)):
        sub = t.startswith("Aldo")
        ar = {"Ferro": ("Aldo", "flat"), "Sala": ("Bruno", "flat"), "Vega": ("Carlos", "flat"),
              "Aldo": ("mató", "nsubj" if sub else "obj"), "Carlos": ("mató", "obj" if sub else "nsubj"),
              "a": ("Carlos" if sub else "Aldo", "case"), ".": ("mató", "punct")}
        if " o " in t:
            ar.update({"Bruno": ("Aldo", "conj"), "o": ("Bruno", "cc")})
        ar = {k: v for k, v in ar.items() if k in t.replace(".", " .").split()}
        d = documento_stanza(t, verbos=("mató",), arbol=ar, upos={"o": "CCONJ", "a": "ADP", ".": "PUNCT"},
                             feats={"mató": "Mood=Ind|Tense=Past|VerbForm=Fin"},
                             entidades=[(n, "PER") for n in (A, B, C) if n in t])
        ch = fragmento(t)
        lote = ejecutar([ch], GeneradorFalso([], [("afirmacion", "mató a", {"s": s, "o": o, "f": F})]),
                        VerificadorFalso(lambda e: "no_sustenta"), documentos={ch.chunk_id: d})
        sin_violaciones(lote, ch)
        por_regla = [c for c in lote.claims if c.decision.reason_code == "verificacion_regla_sintactica"]
        assert bool(por_regla) is (" o " not in t), t


# ------------------------------------------------------------------ A6
def test_a6_millares_ambiguos_quedan_como_texto_y_la_unidad_debe_ser_literal(monkeypatch):
    import re
    import fabricas
    monkeypatch.setattr(fabricas, "_TOKEN", re.compile(r"\d+(?:[.,]\d+)*|\w+|[^\w\s]"))   # «12.000» es una palabra
    casos = {"más de 12.000": ("texto", None, None), "unos 3,000": ("texto", None, None),
             "al menos 1.500.000": ("numero", 1500000.0, None), "unos 3,5": ("numero", 3.5, None)}
    for v, (kind, num, unidad) in casos.items():
        lote = _uno(f"Aldo Ferro mandó {v} hombres.", [P(A)], [("afirmacion", "mandó", {"s": A, "p": "mandó", "v": v, "f": F})])
        ov = lote.claims[0].object_value
        assert (ov.kind.value, ov.number, ov.unit) == (kind, num, unidad), v
    ver = VerificadorFalso()
    lote = _uno("Aldo Ferro mandó 400 hombres.", [P(A)],
                [("afirmacion", "mandó", {"s": A, "p": "mandó", "v": "400 hombres", "tv": "cantidad", "u": u, "f": F})
                 for u in ("naves", "hombres")], ver)
    assert sorted((c.object_value.kind.value, c.object_value.unit) for c in lote.claims) == [("cantidad", "hombres"),
                                                                                             ("texto", None)]
    props = [e["proposicion"] for p in ver.peticiones for e in __import__("json").loads(p.prompt)["elementos"]]
    assert any("leído como número 400, unidad «hombres»" in x for x in props)


# ------------------------------------------------------------------ M1
def test_m1_fechas_por_numeros_completos_y_con_el_anio():
    from s9k_engine.claims import fecha_sustentada
    assert not fecha_sustentada("3", "3 de mayo de 1204")
    assert not fecha_sustentada("120", "1204") and not fecha_sustentada("04", "1204")
    assert fecha_sustentada("1204-05-03", "3 de mayo de 1204") and fecha_sustentada("1204", "3 de mayo de 1204")
    assert not fecha_sustentada("1204-06-03", "3 de mayo de 1204")
    assert fecha_sustentada("2026-12-23", "23/12/2026") and fecha_sustentada("-50", "50 a. C.")
    lote = _uno("Aldo Ferro llegó a Torre Alta el 3 de mayo de 1204.", [P(A), L("Torre Alta")],
                [("afirmacion", "llegó a", {"s": A, "o": "Torre Alta", "t": "3 de mayo de 1204", "tp": "exacta",
                                            "ti": "3", "f": F})])
    t = lote.claims[0].valid_time
    assert t.start is None and not lote.claims[0].decision.auto_accepted


# ------------------------------------------------------------------ M2
def test_m2_factualidad_contrastada_por_argumentos_y_en_valoraciones():
    from fabricas import documento_stanza
    ev = [("evento", "nacimiento", {"tipo": "nacimiento", "part": [A], "lugar": "Villa Roca", "f": F})]
    for t, ar, feats in (("Aldo Ferro no nació en Villa Roca.", {"no": ("nació", "advmod"), "Aldo": ("nació", "nsubj"), "Ferro": ("Aldo", "flat")},
                          {"no": "Polarity=Neg"}),
                         ("Se rumorea que Aldo Ferro nació en Villa Roca.",
                          {"nació": ("rumorea", "ccomp"), "Aldo": ("nació", "nsubj"), "Ferro": ("Aldo", "flat")}, {})):
        d = documento_stanza(t, verbos=("nació", "rumorea"), arbol=ar, upos={"no": "ADV"}, feats=feats)
        ch = fragmento(t)
        lote = ejecutar([ch], GeneradorFalso([P(A), L("Villa Roca")], ev), VerificadorFalso(), documentos={ch.chunk_id: d})
        sin_violaciones(lote, ch)
        assert lote.claims and not any(c.decision.auto_accepted for c in lote.claims), t
    for t, neg in (("Es falso que Aldo Ferro sirviera a Bruno Sala.", None), ("No es cierto que Aldo Ferro sirviera a Bruno Sala.", "No")):
        nucleo = "falso" if neg is None else "cierto"
        ar = {t.split()[0 if neg is None else 1]: (nucleo, "cop"), "sirviera": (nucleo, "csubj"), "que": ("sirviera", "mark"),
              "Aldo": ("sirviera", "nsubj"), "Ferro": ("Aldo", "flat"), "a": ("Bruno", "case"), "Bruno": ("sirviera", "obj"),
              "Sala": ("Bruno", "flat")}
        if neg:
            ar["No"] = (nucleo, "advmod")
        d = documento_stanza(t, verbos=("sirviera",), arbol=ar, upos={nucleo: "ADJ", "que": "SCONJ", "a": "ADP", "No": "ADV"},
                             feats={"No": "Polarity=Neg", "sirviera": "Mood=Sub|VerbForm=Fin"})
        ch = fragmento(t)
        lote = ejecutar([ch], GeneradorFalso([P(A), P(B)], [("afirmacion", "sirviera a", {"s": A, "o": B, "f": F})]),
                        VerificadorFalso(), documentos={ch.chunk_id: d})
        sin_violaciones(lote, ch)
        assert [c.decision.reason_code for c in lote.claims] == ["factualidad_incrustada"], t


# ------------------------------------------------------------------ M3
def test_m3_homonimos_en_la_misma_frase_se_preguntan_distinguiendo_las_menciones():
    ver = VerificadorFalso(identidad=lambda e: "distinta" if "aparición" in e["proposicion"] else "misma")
    lote = _uno("Aldo Ferro, hijo de Aldo Ferro, gobernó Torre Alta.", [P(A), P(A), L("Torre Alta")],
                [("afirmacion", "hijo de", {"s": A, "o": A, "f": F})], ver)
    props = [p.prompt for p in ver.peticiones if "identidad" in (p.system or "")]
    assert any("1.ª aparición" in x and "2.ª aparición" in x for x in props) and not any("Las 2 citas" in x for x in props)
    assert len([e for e in lote.entities if e.preferred_label == A]) == 2


# ------------------------------------------------------------------ M6
def test_m6_una_fila_json_rota_se_quita_sola_y_se_cuenta():
    ok = respuesta_le([P(A), P(B), ("afirmacion", "sirvió a", {"s": A, "o": B, "f": F})])
    rota = ok.replace('{"entidad": "Bruno Sala", "entidad_": {"tipo": "persona"}}',
                      '{"entidad": "Bruno "Sala"", "entidad_": {"tipo": "persona"}}')
    assert rota != ok
    ch = fragmento("Aldo Ferro sirvió a Bruno Sala.")
    lote = ejecutar([ch], GeneradorFalso(lambda q: resultado(rota)), VerificadorFalso())
    sin_violaciones(lote, ch)
    assert lote.chunk_ids_processed == [ch.chunk_id]
    assert lote.metrics.discarded_by_reason.get("extraccion_malformada") == 1
    assert [c.predicate.label_es for c in lote.claims] == ["sirvió a"]
    # Tercera revisión (M6, regla definitiva): respuesta terminada: procesado, con la incidencia y su número.
    assert any(i.code == "filas_perdidas" and "1 fila(s) rota(s)" in i.message_es for i in lote.issues)


# ------------------------------------------------------------------ M8
def test_m8_participante_lugar_o_hablante_no_localizados_dejan_incidencia():
    t = "Aldo Ferro dirigió la defensa de Torre Alta."
    lote = _uno(t, [P(A)], [("evento", "dirigió la defensa", {"tipo": "defensa", "part": [A, "Zoilo Pan"],
                                                               "lugar": "Isla Rota", "f": F})])
    det = [i.message_es for i in lote.issues if i.code == "extremo_no_localizado"]
    assert any("Zoilo Pan" in x for x in det) and any("Isla Rota" in x for x in det)
    lote = _uno("Aldo Ferro sirvió a Bruno Sala.", [P(A), P(B)],
                [("afirmacion", "sirvió a", {"s": A, "o": B, "f": "+ hecho personaje", "h": "Zoilo Pan", "vh": "dijo"})])
    assert any("Zoilo Pan" in i.message_es for i in lote.issues if i.code == "extremo_no_localizado")
    assert not any(c.decision.auto_accepted for c in lote.claims)
    lote = _uno("Aldo Ferro sirvió a Bruno Sala.", [P(A), P(B)],
                [("afirmacion", "sirvió a", {"s": A, "o": B, "f": "+ hecho personaje"})])
    assert [c.decision.reason_code for c in lote.claims] == ["personaje_sin_hablante"]


# ------------------------------------------------------------------ Tanda 2
def test_a7_la_extraccion_reserva_plazo_para_verificar(monkeypatch):
    import s9k_engine.engine as E

    class Reloj:
        t = 0.0
    class TM:
        monotonic = staticmethod(lambda: Reloj.t)
    monkeypatch.setattr(E, "time", TM)

    class G(GeneradorFalso):
        def generate(self, q):
            Reloj.t += 300
            return super().generate(q)

    class V(VerificadorFalso):
        def generate(self, q):
            Reloj.t += 30
            return super().generate(q)
    chs, ini = [], 0
    for i in range(30):
        x = f"Aldo Ferro sirvió a Bruno Sala {'z' * (i + 1)}."
        chs.append(fragmento(x, seq=i, inicio=ini))
        ini += len(x) + 1
    lote = ejecutar(chs, G([P(A), P(B)], [("afirmacion", "sirvió a", {"s": A, "o": B, "f": F})]),
                    V(identidad=lambda e: "misma"), plazo=7200.0)
    sin_violaciones(lote, *chs)
    assert len(lote.chunk_ids_processed) >= 10 and lote.claims and lote.claims[0].decision.auto_accepted


def test_m4_candidatas_del_antecesor_si_de_hermana_o_mas_restringidas_no():
    """La cadena de antecesores llega en `EngineContext.ambito.cadena` (raíz y campaña): una partida se vincula
    con lo publicado en su campaña; una partida hermana o un nivel más restrictivo no se usan ni se envían."""
    from s9k_contrato.comun import AmbitoRef, Etiqueta, NivelAmbito, NivelVisibilidad
    from s9k_contrato.conocimiento import Evidence
    from s9k_contrato.ids import derive_id, sha256_de
    from s9k_contrato.motor import EntityCandidate
    from fabricas import VAULT, DOC, BusquedaFalsa, contexto, AnalizadorFalso
    from s9k_engine.engine import MotorIntegrado
    raiz, camp = derive_id("amb", VAULT, "raiz"), derive_id("amb", VAULT, "campana")
    p1, p2 = (derive_id("amb", VAULT, x) for x in ("p1", "p2"))
    amb = AmbitoRef(ambito_id=p1, nivel=NivelAmbito.partida, cadena=[raiz, camp])
    t = "Aldo Ferro dirigió la defensa de Torre Alta."
    ch = fragmento(t).model_copy(update={"schema_version": "1.2.0", "ambito": amb,
                                         "visibilidad_documental": NivelVisibilidad.partida})
    q = "Aldo Ferro vivía en Isla Rota."
    for ambito_c, nivel_c, usada in ((camp, NivelVisibilidad.partida, True), (raiz, NivelVisibilidad.partida, True),
                                     (p2, NivelVisibilidad.partida, False), (p1, NivelVisibilidad.secreto, False)):
        cand = EntityCandidate(entity_id=derive_id("ent", VAULT, "otra"), preferred_label=A,
                               entity_type=Etiqueta(code="persona", label_es="persona"), ambito_id=ambito_c,
                               nivel_visibilidad=nivel_c,
                               evidences=[Evidence(evidence_id=derive_id("evd", VAULT, "x"), document_id=DOC,
                                                   source_hash=sha256_de(b"z"), chunk_id=derive_id("chk", VAULT, "z"),
                                                   quote=q, char_start=0, char_end=len(q), anchor_verified=True)])
        v = VerificadorFalso(identidad=lambda e: "misma")
        ctx = contexto(GeneradorFalso([P(A), L("Torre Alta")],
                                      [("afirmacion", "dirigió la defensa de", {"s": A, "o": "Torre Alta", "f": F})]),
                       v, BusquedaFalsa([cand]))
        ctx.ambito, ctx.nivel_lote = amb, NivelVisibilidad.partida
        lote = MotorIntegrado(analizador=AnalizadorFalso({})).process([ch], ctx)
        vinculada = bool(lote.identity_operations) and all(c.subject_id == cand.entity_id for c in lote.claims)
        assert vinculada is usada and any(q in p.prompt for p in v.peticiones) is usada, (ambito_c, nivel_c)


def test_m5_la_condicion_distingue_reglas():
    t = ("Si un viajero porta un salvoconducto, puede cruzar la muralla. "
         "Si un viajero paga el peaje, puede cruzar la muralla.")
    lote = _uno(t, [], [("regla", "puede cruzar", {"s": "viajero", "cond": c, "o": "la muralla", "f": "+ condicional documento"})
                        for c in ("un viajero porta un salvoconducto", "un viajero paga el peaje")])
    conds = sorted(q.value.original_text for c in lote.claims for q in c.qualifiers if q.code == "condicion")
    assert conds == ["un viajero paga el peaje", "un viajero porta un salvoconducto"]


def test_m7_el_id_de_entidad_no_depende_de_que_fragmentos_entran():
    def id_de(base, n):
        chs, ini = [], 0
        for i in range(6):
            x = f"Roldán Vega vio la torre número {i}."
            chs.append(fragmento(x, seq=base + i, inicio=ini))
            ini += len(x) + 1
        lote = ejecutar(chs[:n], GeneradorFalso(lambda q: resultado(respuesta_le([P("Roldán Vega")]))),
                        VerificadorFalso(identidad=lambda e: "misma"))
        return lote.entities[0].entity_id
    for base in (0, 10, 20, 30):
        assert len({id_de(base, n) for n in (2, 4, 6)}) == 1, base


def test_bajas_cache_de_ids_ajenos_lote_vacio_y_codigo_de_salida():
    class Ajenos(VerificadorFalso):
        n = 0

        def generate(self, req):
            self.n += 1
            if self.n == 1:
                return resultado('{"c77":"sustenta"}')
            return super().generate(req)
    v = Ajenos()
    lote = _uno("Aldo Ferro sirvió a Bruno Sala.", [P(A), P(B)], [("afirmacion", "sirvió a", {"s": A, "o": B, "f": F})], v)
    assert v.n >= 2 and lote.claims and lote.claims[0].decision.auto_accepted
    import pytest
    with pytest.raises(ValueError, match="ENTRADA_VACIA"):
        ejecutar([], GeneradorFalso(), VerificadorFalso())
    from medicion.comparar_variantes import SALIDA_DOCUMENTOS_CON_EXCEPCION, codigo_salida
    assert codigo_salida(None, False, [{"documento": "d", "er9": {"outcome": "excepcion"}}], ["er9"]) == \
        SALIDA_DOCUMENTOS_CON_EXCEPCION
    assert codigo_salida(None, False, [{"documento": "d", "er9": {"outcome": "completo"}}], ["er9"]) == 0
