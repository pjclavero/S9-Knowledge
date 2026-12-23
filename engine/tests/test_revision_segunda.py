"""B02.4, segunda revisión independiente de 008b1cf8: una prueba por defecto corregido. Nombres inventados."""
from __future__ import annotations

from fabricas import GeneradorFalso, VerificadorFalso, ejecutar, fragmento
from test_motor import sin_violaciones

F = "+ hecho narrador"
A, B = "Aldo Ferro", "Bruno Sala"


def P(t):
    return ("entidad", t, {"tipo": "persona"})


def L(t):
    return ("entidad", t, {"tipo": "lugar"})


def _uno(texto, e, r, ver=None, **k):
    ch = fragmento(texto)
    lote = ejecutar([ch], GeneradorFalso(e, r), ver or VerificadorFalso(identidad=lambda e: "misma"), **k)
    sin_violaciones(lote, ch)
    return lote


def _publicado(lote):
    """Lo que se publica, por nombres: entidades (tipo, alias, decisión) y afirmaciones (extremos, decisión)."""
    nombre = {e.entity_id: e.preferred_label for e in lote.entities}
    ents = sorted((e.preferred_label, e.entity_type.code, tuple(a.text for a in e.aliases), e.decision.status.value,
                   e.decision.auto_accepted) for e in lote.entities)
    afs = sorted((nombre.get(c.subject_id), c.predicate.label_es,
                  nombre.get(getattr(c, "object_entity_id", None)), c.decision.status.value, c.decision.auto_accepted)
                 for c in lote.claims)
    return ents, afs


# ------------------------------------------------------------------ N1
def test_n1_publicar_con_un_alias_rechazado_es_publicar_sin_ese_alias():
    rechaza = VerificadorFalso(lambda e: "no_sustenta" if "también se llama" in e["proposicion"] else "sustenta",
                               lambda e: "misma")
    casos = [
        ("Aldo Ferro y Bruno Sala, llamado el Zurdo. Bruno Sala mató a Carlos Vega.",
         [P(A), P("Carlos Vega")], ("alias", "Aldo Ferro y Bruno Sala, llamado el Zurdo",
                                    {"nombre": A, "alias": B, "tipo_alias": "alias"}),
         [("afirmacion", "mató a", {"s": B, "o": "Carlos Vega", "f": F})]),
        ("Aldo Ferro mandó la Liga Austral. La Liga Austral fundó Torre Alta.",
         [P(A), L("Torre Alta")], ("alias", "Aldo Ferro mandó la Liga Austral",
                                   {"nombre": A, "alias": "Liga Austral", "tipo_alias": "apodo"}),
         [("afirmacion", "fundó", {"s": "Liga Austral", "o": "Torre Alta", "f": F})]),
    ]
    for texto, ents, alias, hechos in casos:
        con = _uno(texto, ents + [alias], hechos, rechaza)
        sin = _uno(texto, ents, hechos, rechaza)
        assert _publicado(con) == _publicado(sin), texto
        assert not any(c.decision.auto_accepted and A == next(e.preferred_label for e in con.entities
                                                              if e.entity_id == c.subject_id)
                       for c in con.claims), texto


# ------------------------------------------------------------------ N2
def test_n2_cantidad_estructurada_solo_con_un_numero_simple_y_su_unidad():
    from fabricas import documento_stanza

    def leido(frase, unidad, lemas=None):
        t = f"Aldo Ferro mandó {frase}."
        docs = {fragmento(t).chunk_id: documento_stanza(t, lemas=lemas)} if lemas else None
        lote = _uno(t, [P(A)], [("afirmacion", "mandó", {"s": A, "p": "mandó", "v": frase, "tv": "cantidad",
                                                          "u": unidad, "f": F})], documentos=docs)
        v = lote.claims[0].object_value
        return v.kind.value, v.number, v.unit

    for frase, unidad in (("12 000 hombres", "hombres"), ("12 mil hombres", "hombres"),
                          ("3 millones de monedas", "monedas"), ("entre 40 y 50 naves", "naves"),
                          ("10-12 naves", "naves"), ("2d6 puntos", "puntos"), ("1/2 legua", "legua"),
                          ("12 naves y 300 hombres", "hombres")):
        assert leido(frase, unidad) == ("texto", None, None), frase
    assert leido("12 naves", "naves") == ("cantidad", 12.0, "naves")
    assert leido("más de 300 naves", "naves")[:2] == ("cantidad", 300.0)
    assert leido("12 naves", "nave") == ("texto", None, None)                  # sin lema, no se supone
    assert leido("12 naves", "nave", {"naves": "nave"}) == ("cantidad", 12.0, "nave")


# ------------------------------------------------------------------ M1/N5
def test_n5_fecha_sin_contraste_conserva_el_texto_sin_valor_y_sin_perder_el_hecho():
    from s9k_engine.claims import contraste_fecha as c
    assert c(["1204-05-03"], "3 de mayo de 1204") == c(["1204"], "en el año 1204") == "sustentada"
    assert c(["1302", "1305"], "de 1302 a 1305") == "sustentada"
    for v, o in (("-50", "50 a. C."), ("50", "50 a. C."), ("1204-05-03", "3/5/1204"), ("1204-03-05", "3/5/1204"),
                 ("1204-05-03", "3 mai 1204"), ("1204-05-03", "May 3, 1204"), ("12", "siglo 12"), ("1204", "1.204")):
        assert c([v], o) == "sin_contraste", (v, o)
    for v, o in (("120", "1204"), ("3", "3 de mayo de 1204"), ("1204-06-03", "3 de mayo de 1204")):
        assert c([v], o) == "inventada", (v, o)
    for t, ti in (("siglo 12", "12"), ("3/5/1204", "1204-05-03"), ("3 mai 1204", "1204-05-03")):
        lote = _uno(f"Aldo Ferro llegó a Torre Alta el {t}.", [P(A), L("Torre Alta")],
                    [("afirmacion", "llegó a", {"s": A, "o": "Torre Alta", "t": t, "tp": "exacta", "ti": ti, "f": F})])
        vt = lote.claims[0].valid_time
        assert (vt.start, vt.precision.value, vt.original_text) == (None, "desconocida", t), t
        assert lote.claims[0].decision.auto_accepted, t


def test_n5_modalidad_contrastada_inciso_y_rumor_por_mas_de_un_enlace():
    from fabricas import documento_stanza
    posible = {"Es": ("posible", "cop"), "que": ("sirviera", "mark"), "sirviera": ("posible", "csubj"),
               "Aldo": ("sirviera", "nsubj"), "Ferro": ("Aldo", "flat"), "a": ("Bruno", "case"),
               "Bruno": ("sirviera", "obj"), "Sala": ("Bruno", "flat")}
    for t, f, ok in (("Es posible que Aldo Ferro sirviera a Bruno Sala.", "+ posible narrador", True),
                     ("Es posible que Aldo Ferro sirviera a Bruno Sala.", F, False),
                     ("No es posible que Aldo Ferro sirviera a Bruno Sala.", "+ posible narrador", False)):
        ar = dict(posible, **({"es": ("posible", "cop"), "No": ("posible", "advmod")} if t.startswith("No") else {}))
        if t.startswith("No"):
            del ar["Es"]
        ch = fragmento(t)
        d = documento_stanza(t, verbos=("sirviera",), arbol=ar, upos={"posible": "ADJ", "Es": "AUX", "es": "AUX",
                                                                      "No": "ADV"}, feats={"No": "Polarity=Neg"})
        lote = ejecutar([ch], GeneradorFalso([P(A), P(B)], [("afirmacion", "sirviera a", {"s": A, "o": B, "f": f})]),
                        VerificadorFalso(), documentos={ch.chunk_id: d})
        assert [c.decision.auto_accepted for c in lote.claims] == [ok], (t, f)
    ev = [("evento", "nacimiento", {"tipo": "nacimiento", "part": [A], "lugar": "Villa Roca", "t": "1120",
                                    "tp": "exacta", "ti": "1120", "f": F})]
    t = "Aldo Ferro (Villa Roca, 1120) nunca visitó Valdeluz."
    ar = {"Ferro": ("Aldo", "flat"), "Aldo": ("visitó", "nsubj"), "(": ("Villa", "punct"), "Villa": ("Aldo", "parataxis"),
          "Roca": ("Villa", "flat"), ",": ("1120", "punct"), "1120": ("Villa", "nmod"), ")": ("Villa", "punct"),
          "nunca": ("visitó", "advmod"), "Valdeluz": ("visitó", "obj")}
    ch = fragmento(t)
    d = documento_stanza(t, verbos=("visitó",), arbol=ar, upos={"nunca": "ADV"}, feats={"nunca": "Polarity=Neg"})
    lote = ejecutar([ch], GeneradorFalso([P(A), L("Villa Roca")], ev), VerificadorFalso(), documentos={ch.chunk_id: d})
    assert lote.claims and all(c.decision.auto_accepted and c.polarity.value == "afirmativa" for c in lote.claims)
    # Rumor con los argumentos colgados del verbo de decir (no de la completiva): sigue sin ser del narrador.
    t = "Se rumorea que Aldo Ferro nació en Villa Roca en 1120."
    for ar in ({"Se": ("rumorea", "expl"), "nació": ("rumorea", "ccomp"), "Aldo": ("nació", "nsubj"),
                "Ferro": ("Aldo", "flat"), "Villa": ("nació", "obl"), "Roca": ("Villa", "flat"), "1120": ("nació", "obl")},
               {"Se": ("rumorea", "expl"), "nació": ("rumorea", "ccomp"), "Aldo": ("rumorea", "nsubj"),
                "Ferro": ("Aldo", "flat"), "Villa": ("rumorea", "obl"), "Roca": ("Villa", "flat"), "1120": ("rumorea", "obl")}):
        ch = fragmento(t)
        d = documento_stanza(t, verbos=("nació", "rumorea"), arbol=ar)
        lote = ejecutar([ch], GeneradorFalso([P(A), L("Villa Roca")], ev), VerificadorFalso(), documentos={ch.chunk_id: d})
        assert lote.claims and not any(c.decision.auto_accepted for c in lote.claims), ar["Aldo"]


# ------------------------------------------------------------------ A4
def test_a4_un_veredicto_perdido_no_arrastra_ajenos_ni_deja_procesados_sin_publicar():
    from fabricas import resultado, respuesta_le
    textos = ["Aldo Ferro sirvió a Bruno Sala.", "Aldo Ferro atacó Torre Alta.", "Aldo Ferro visitó Puerto Gris.",
              "Dario Luz fundó Isla Rota."]
    resp = [[P(A), P(B), ("afirmacion", "sirvió a", {"s": A, "o": B, "f": F})],
            [P(A), L("Torre Alta"), ("afirmacion", "atacó", {"s": A, "o": "Torre Alta", "f": F})],
            [P(A), L("Puerto Gris"), ("afirmacion", "visitó", {"s": A, "o": "Puerto Gris", "f": F})],
            [P("Dario Luz"), L("Isla Rota"), ("afirmacion", "fundó", {"s": "Dario Luz", "o": "Isla Rota", "f": F})]]

    def lanzar(falla, identidad):
        class X(VerificadorFalso):
            def generate(self, q):
                if "identidad" not in (q.system or "") and falla in q.prompt:
                    raise TimeoutError()
                return super().generate(q)
        chs, ini = [], 0
        for i, t in enumerate(textos):
            chs.append(fragmento(t, seq=i, inicio=ini))
            ini += len(t) + 1
        g = GeneradorFalso(lambda q: next(resultado(respuesta_le(r)) for t, r in zip(textos, resp) if t in q.prompt))
        lote = ejecutar(chs, g, X(identidad=lambda e: identidad))
        sin_violaciones(lote, *chs)
        hechos = {c.evidence_ids[0]: c for c in lote.claims}
        texto_de = {e.evidence_id: e.quote for e in lote.evidences}
        procesados = {t for c in chs for t in [c.text] if c.chunk_id in lote.chunk_ids_processed}
        publicados = {texto_de[k] for k, c in hechos.items() if c.decision.auto_accepted}
        return procesados, publicados

    # Homónimos que el verificador separa («distinta»): perder el veredicto del tercero solo lo deja pendiente a él.
    proc, pub = lanzar("visitó", "distinta")
    assert proc == pub == {textos[0], textos[1], textos[3]}
    # Falla el fragmento del ancla de «Aldo Ferro» (tercera revisión, T2): solo él queda pendiente; lo que falta de
    # los demás (la entidad con otra ancla) se pregunta, y se publican.
    proc, pub = lanzar("sirvió", "misma")
    assert proc == pub == {textos[1], textos[2], textos[3]}


# ------------------------------------------------------------------ M6
def test_m6_comilla_impar_o_llave_sin_cerrar_dejan_pendiente_con_las_filas_perdidas():
    from fabricas import resultado, respuesta_le
    filas = respuesta_le([P(A), P(B), ("afirmacion", "sirvió a", {"s": A, "o": B, "f": F})]).replace("}}, {", "}},\n{")
    for rota in (filas.replace('"entidad": "Aldo Ferro"', '"entidad": "Aldo "Ferro"'),
                 filas.replace('"entidad": "Bruno Sala", "entidad_": {"tipo": "persona"}}',
                               '"entidad": "Bruno Sala", "entidad_": {"tipo": "persona"}')):
        assert rota != filas
        ch = fragmento("Aldo Ferro sirvió a Bruno Sala.")
        lote = ejecutar([ch], GeneradorFalso(lambda q, r=rota: resultado(r)), VerificadorFalso())
        sin_violaciones(lote, ch)
        # Tercera revisión (M6): se cuentan las filas perdidas y el fragmento queda pendiente, nunca «completo».
        assert lote.chunk_ids_pending == [ch.chunk_id] and lote.outcome.value == "parcial"
        assert any(i.code == "respuesta_incompleta" and "1 fila(s) perdida(s) de 3" in i.message_es
                   for i in lote.issues)


# ------------------------------------------------------------------ M8
def test_m8_participante_o_lugar_repetidos_en_la_cita_dejan_incidencia():
    t = "Aldo Ferro venció porque Aldo Ferro resistió en Torre Alta y volvió a Torre Alta."
    lote = _uno(t, [P(A), L("Torre Alta")],
                [("evento", "victoria", {"tipo": "victoria", "part": [A], "lugar": "Torre Alta", "f": F})])
    detalles = [i.message_es for i in lote.issues if i.code == "extremo_ambiguo"]
    assert len(detalles) == 2 and any("«Aldo Ferro»" in d for d in detalles) and any("«Torre Alta»" in d for d in detalles)


# ------------------------------------------------------------------ N3
def test_n3_denominacion_con_adverbio_o_auxiliar_intercalado_es_alias_por_sintaxis():
    from fabricas import documento_stanza
    for p, upos in (("conocido también como", {"también": "ADV"}), ("mejor conocido como", {"mejor": "ADV"}),
                    ("ha sido llamado", {"ha": "AUX", "sido": "AUX"}), ("llamado comúnmente", {"comúnmente": "ADV"})):
        t = f"Aldo Ferro, {p} Zurdo Negro, gobernó Torre Alta."
        ch = fragmento(t)
        d = documento_stanza(t, upos=upos)
        lote = ejecutar([ch], GeneradorFalso([P(A), L("Torre Alta")],
                                             [("afirmacion", p, {"s": A, "p": p, "o": "Zurdo Negro", "f": F})]),
                        VerificadorFalso(identidad=lambda e: "misma"), documentos={ch.chunk_id: d})
        sin_violaciones(lote, ch)
        assert not lote.claims, p                                   # nunca un hecho entre el nombre y su alias
        aldo = next(e for e in lote.entities if e.preferred_label == A)
        assert [a.text for a in aldo.aliases] == ["Zurdo Negro"], p
        assert all(e.preferred_label != "Zurdo Negro" for e in lote.entities), p


# ------------------------------------------------------------------ M4
def test_m4_sin_ambito_o_nivel_en_la_candidata_o_en_el_lote_no_se_supone_nada():
    from s9k_contrato.comun import AmbitoRef, Etiqueta, NivelAmbito, NivelVisibilidad
    from s9k_contrato.conocimiento import Evidence
    from s9k_contrato.ids import ambito_raiz, derive_id, sha256_de
    from s9k_contrato.motor import EntityCandidate
    from fabricas import VAULT, DOC, BusquedaFalsa, contexto, AnalizadorFalso
    from s9k_engine.engine import MotorIntegrado
    raiz = ambito_raiz(VAULT)
    p1, p2 = (derive_id("amb", VAULT, x) for x in ("p1", "p2"))
    amb = AmbitoRef(ambito_id=p1, nivel=NivelAmbito.partida, cadena=[raiz])
    t, q = "Aldo Ferro atacó Torre Alta.", "Aldo Ferro vivía en Isla Rota."
    for con_ambito, ambito_c, nivel_c, usada in ((True, None, None, False), (True, p1, None, False),
                                                 (True, None, NivelVisibilidad.partida, False),
                                                 (False, p2, NivelVisibilidad.partida, False),
                                                 (True, p1, NivelVisibilidad.partida, True)):
        ch = fragmento(t)
        if con_ambito:
            ch = ch.model_copy(update={"schema_version": "1.2.0", "ambito": amb,
                                       "visibilidad_documental": NivelVisibilidad.partida})
        cand = EntityCandidate(entity_id=derive_id("ent", VAULT, "otra"), preferred_label=A,
                               entity_type=Etiqueta(code="persona", label_es="persona"), ambito_id=ambito_c,
                               nivel_visibilidad=nivel_c,
                               evidences=[Evidence(evidence_id=derive_id("evd", VAULT, "x"), document_id=DOC,
                                                   source_hash=sha256_de(b"z"), chunk_id=derive_id("chk", VAULT, "z"),
                                                   quote=q, char_start=0, char_end=len(q), anchor_verified=True)])
        v = VerificadorFalso(identidad=lambda e: "misma")
        ctx = contexto(GeneradorFalso([P(A), L("Torre Alta")], [("afirmacion", "atacó", {"s": A, "o": "Torre Alta", "f": F})]),
                       v, BusquedaFalsa([cand]))
        if con_ambito:
            ctx.ambito, ctx.nivel_lote = amb, NivelVisibilidad.partida
        lote = MotorIntegrado(analizador=AnalizadorFalso({})).process([ch], ctx)
        caso = (con_ambito, ambito_c, nivel_c)
        assert bool(lote.identity_operations) is usada and any(q in p.prompt for p in v.peticiones) is usada, caso
        assert any(i.code == "candidata_fuera_de_alcance" for i in lote.issues) is not usada, caso


# ------------------------------------------------------------------ N4
def test_n4_con_el_presupuesto_justo_se_extrae_menos_y_se_verifica_todo_lo_extraido(tmp_path, monkeypatch):
    """Ejecutor real con Ollama simulado (tiempos de un caso alto: 500 s por extracción, 60 s por verificación):
    con 5.400 s no se extrae todo para no verificar nada; lo extraído se verifica dentro del tope, el código de
    salida lo dice y el documento no cuenta como par completo."""
    import json
    import sys
    from fabricas import AnalizadorFalso, respuesta_le
    from medicion import comparar_variantes as CV
    from s9k_engine.engine import MotorIntegrado
    chs, ini = [], 0
    for i in range(12):
        x = f"Aldo{chr(97 + i) * 3} Ferro atacó Villa{chr(65 + i) * 4} Alta."
        chs.append(fragmento(x, seq=i, inicio=ini))
        ini += len(x) + 1
    conj = tmp_path / "c"
    conj.mkdir()
    (conj / "fragmentos.jsonl").write_text("\n".join(c.model_dump_json() for c in chs))
    (conj / "analisis.json").write_text(json.dumps({chs[0].document_id: MotorIntegrado(analizador=AnalizadorFalso({}))
                                                    .analizar(chs)}))
    pedidos = []

    def pedir(self, cuerpo):
        pedidos.append(cuerpo)
        p = cuerpo["messages"][-1]["content"]
        if cuerpo.get("format"):
            txt = json.dumps({e["id"]: "misma" if "distinta" in str(cuerpo["format"]) else "sustenta"
                              for e in json.loads(p)["elementos"]})
            s = 60
        else:
            c = next(c for c in chs if c.text in p)
            w = c.text[:-1].split(" atacó ")
            txt = respuesta_le([P(w[0]), L(w[1]), ("afirmacion", "atacó", {"s": w[0], "o": w[1], "f": F})])
            s = 500
        return {"message": {"content": txt}, "done_reason": "stop", "eval_count": 100, "prompt_eval_count": 1000,
                "eval_duration": s * 1e9, "prompt_eval_duration": 0, "load_duration": 0}
    monkeypatch.setattr(CV.Ollama, "_pedir", pedir)
    monkeypatch.setattr(CV.CargaUnica, "comprobar", lambda s: None)
    monkeypatch.setenv("S9K_OLLAMA_URL", "http://ollama.invalid")
    monkeypatch.delenv("S9K_IA_GUARDA_CMD", raising=False)
    monkeypatch.setitem(sys.modules, "stanza", sys.modules.get("stanza"))     # main() prohíbe Stanza: se restaura

    def lanzar(seg):
        sal = tmp_path / f"s{seg}"
        rc = CV.main(["--conjunto", str(conj), "--salida", str(sal), "--max-segundos", str(seg),
                      "--max-tokens", "9999999", "--carga-unica"])
        return rc, json.loads((sal / "resumen.json").read_text())
    rc, r = lanzar(5400)
    f = r["documentos"][0]["ER"]
    assert rc == CV.SALIDA_PRESUPUESTO_AGOTADO and r["pares_completos"] == 0 and f["agotado"]
    assert f["outcome"] == "parcial" and r["presupuesto"]["usados_s"] <= 5400
    assert f["procesados"] >= 6 and f["aceptadas"] == f["procesados"] == r["fragmentos_procesados"]["ER"]
    assert f["procesados"] + f["pendientes"] == 12
    assert all(c["options"]["num_predict"] == 3072 for c in pedidos if not c.get("format"))   # --max-salida
    # Presupuesto en el que la reserva fija sin la próxima extracción se pasaría del tope al verificar.
    rc, r = lanzar(3330)
    f = r["documentos"][0]["ER"]
    assert rc == CV.SALIDA_PRESUPUESTO_AGOTADO and r["presupuesto"]["usados_s"] <= 3330
    assert f["procesados"] >= 1 and f["aceptadas"] == f["procesados"]
    rc, r = lanzar(9000)
    assert rc == 0 and r["pares_completos"] == 1 and r["documentos"][0]["ER"]["aceptadas"] == 12
