"""B02.4, tercera revisión independiente de 6c6fc04e. Propiedades con generador aleatorio y semillas fijas (alias
verificado antes de agrupar, rotura de una respuesta, orden de los fragmentos) y una prueba por punto. Nombres
inventados; el doble del verificador decide por nombre, alias y cita."""
from __future__ import annotations

import hashlib
import json
import random
import re
import sys

from fabricas import (AnalizadorFalso, BusquedaFalsa, GeneradorFalso, VerificadorFalso, contexto, documento_stanza,
                      ejecutar, fragmento, respuesta_le, resultado)
from test_motor import sin_violaciones

F = "+ hecho narrador"
A = "Aldo Ferro"
NOMBRES = ["Aldo Ferro", "Bruno Sala", "Carlos Vega", "Dario Luz", "Zurdo Negro", "Halcón Gris"]
LUGARES = ["Torre Alta", "Villa Roca", "Puerto Gris"]


def P(t):
    return ("entidad", t, {"tipo": "persona"})


def L(t):
    return ("entidad", t, {"tipo": "lugar"})


def _h(*partes) -> int:
    return int(hashlib.sha256("|".join(partes).encode()).hexdigest(), 16)


def _huella(lote, solo_publicado=False):
    """Lo publicado por nombres (entidades con alias y decisión; afirmaciones con sus extremos) y los fragmentos."""
    ents = {e.entity_id: (e.preferred_label, e.entity_type.code, tuple(sorted(a.text for a in e.aliases)),
                          e.decision.reason_code, e.decision.auto_accepted) for e in lote.entities}
    afs = [((ents.get(c.subject_id) or ("?",))[0], c.predicate.label_es, ents.get(getattr(c, "object_entity_id", None)),
            c.decision.auto_accepted, c.decision.status.value) for c in lote.claims]
    if solo_publicado:
        return (sorted((e for e in ents.values() if e[4]), key=str), sorted((a for a in afs if a[3]), key=str))
    return (sorted(ents.values(), key=str), sorted(afs, key=str), sorted(lote.chunk_ids_processed),
            sorted(lote.chunk_ids_pending))


def _documento(r: random.Random):
    """Fragmentos con alias («X, apodado Y» / «X, llamado Y»), ataques y servicios; filas como las daría el modelo."""
    textos, filas = [], []
    for _ in range(r.randint(1, 4)):
        frases, xs = [], []
        for _ in range(r.randint(1, 4)):
            a, b = r.sample(NOMBRES, 2)
            u = r.random()
            if u < .45:
                v = r.choice(("apodado", "llamado"))
                frases.append(f"{a}, {v} {b}, calló.")
                xs += [P(a)] + ([P(b)] if r.random() < .5 else [])
                xs.append(("alias", f"{a}, {v} {b}", {"nombre": a, "alias": b, "tipo_alias": "apodo"}))
            elif u < .72:
                lg = r.choice(LUGARES)
                frases.append(f"{a} atacó {lg}.")
                xs += [P(a), L(lg), ("afirmacion", "atacó", {"s": a, "o": lg, "f": F})]
            else:
                frases.append(f"{a} sirvió a {b}.")
                xs += [P(a), P(b), ("afirmacion", "sirvió a", {"s": a, "o": b, "f": F})]
        textos.append(" ".join(frases))
        filas.append(xs)
    return textos, filas


class _Doble:
    """Verificador que decide por nombre, alias y cita (soporte) y por proposición y citas (identidad)."""

    def __init__(self, sal: str):
        self.sal = sal

    def acepta(self, nombre, alias, cita) -> bool:
        return _h(self.sal, nombre, alias, cita) % 2 == 0

    def soporte(self, e):
        m = re.search(r"«(.+?)» también se llama «(.+?)»", e["proposicion"])
        if not m:
            return "sustenta"
        return "sustenta" if self.acepta(m[1], m[2], e["citas"][0]) else "no_sustenta"

    def identidad(self, e):
        return ("misma", "misma", "distinta")[_h(self.sal, e["proposicion"], *e["citas"],
                                                 *e.get("citas_candidata", [])) % 3]


def _lanzar(textos, filas, doble, orden=None):
    chs, ini = [], 0
    for i, t in enumerate(textos):
        chs.append(fragmento(t, seq=i, inicio=ini))
        ini += len(t) + 1

    def gen(q):
        for t, x in sorted(zip(textos, filas), key=lambda z: -len(z[0])):
            if t in q.prompt:
                return resultado(respuesta_le(x))
    entrada = [chs[i] for i in orden] if orden else chs
    lote = ejecutar(entrada, GeneradorFalso(gen), VerificadorFalso(doble.soporte, doble.identidad))
    sin_violaciones(lote, *chs)
    return lote


# ------------------------------------------------------------------ propiedades
def test_propiedad_1_alias_rechazado_es_lo_mismo_que_sin_ese_alias_en_cualquier_orden():
    """T1: cada enlace de alias (nombre, alias, cita) se verifica por sí mismo antes de agrupar. Con el alias
    rechazado, el lote es el mismo que si el modelo no lo hubiera dado, aparezca antes o después el nombre."""
    con_rechazo = 0
    for semilla in range(260):
        r = random.Random(semilla)
        textos, filas = _documento(r)
        if len(set(textos)) < len(textos):
            continue
        d = _Doble(str(semilla))
        rechazado = lambda x: x[0] == "alias" and not d.acepta(x[2]["nombre"], x[2]["alias"], x[1])
        if not any(rechazado(x) for xs in filas for x in xs):
            continue
        con_rechazo += 1
        sin = [[x for x in xs if not rechazado(x)] for xs in filas]
        assert _huella(_lanzar(textos, filas, d)) == _huella(_lanzar(textos, sin, d)), (semilla, textos)
    assert con_rechazo > 120


def test_propiedad_1b_alias_igual_al_ancla_se_verifica_y_rechazado_no_une():
    """El caso del revisor: el nombre del alias aparece ANTES (sería el ancla). Se pregunta y, rechazado, «Bruno
    Sala mató a Carlos Vega» no se publica como hecho de «Aldo Ferro»."""
    t = "Bruno Sala atacó Torre Alta. Aldo Ferro, apodado Bruno Sala, mató a Carlos Vega."
    v = VerificadorFalso(lambda e: "no_sustenta" if "también se llama" in e["proposicion"] else "sustenta",
                         lambda e: "misma")
    lote = ejecutar([fragmento(t)], GeneradorFalso(
        [P("Bruno Sala"), L("Torre Alta"), P(A), P("Carlos Vega"),
         ("alias", "Aldo Ferro, apodado Bruno Sala", {"nombre": A, "alias": "Bruno Sala", "tipo_alias": "apodo"})],
        [("afirmacion", "atacó", {"s": "Bruno Sala", "o": "Torre Alta", "f": F}),
         ("afirmacion", "mató a", {"s": A, "o": "Carlos Vega", "f": F})]), v)
    assert any("«Aldo Ferro» también se llama «Bruno Sala»" in p.prompt for p in v.peticiones)
    nombre = {e.entity_id: e.preferred_label for e in lote.entities}
    assert not any(e.aliases for e in lote.entities)
    assert {(nombre[c.subject_id], c.predicate.label_es) for c in lote.claims} == {("Bruno Sala", "atacó"),
                                                                                   (A, "mató a")}


def test_propiedad_3_el_orden_de_los_fragmentos_no_cambia_lo_publicado():
    for semilla in range(120):
        r = random.Random(1000 + semilla)
        textos, filas = _documento(r)
        if len(set(textos)) < len(textos) or len(textos) < 2:
            continue
        d = _Doble(str(semilla))
        base = _huella(_lanzar(textos, filas, d), solo_publicado=True)
        orden = list(range(len(textos)))
        random.Random(semilla).shuffle(orden)
        assert _huella(_lanzar(textos, filas, d, orden), solo_publicado=True) == base, (semilla, orden)


def test_propiedad_2_romper_una_respuesta_deja_pendiente_solo_su_fragmento(tmp_path, monkeypatch):
    """T2, en el ejecutor real con Ollama simulado: una respuesta de verificación rota (no JSON) se reintenta una
    vez; si sigue rota, solo su fragmento queda pendiente; la rota no se graba como definitiva y, al relanzar con
    respuesta buena, el resultado es el mismo que sin fallo."""
    from medicion import comparar_variantes as CV
    from s9k_engine.engine import MotorIntegrado
    monkeypatch.setattr(CV.CargaUnica, "comprobar", lambda s: None)
    monkeypatch.setenv("S9K_OLLAMA_URL", "http://ollama.invalid")
    monkeypatch.delenv("S9K_IA_GUARDA_CMD", raising=False)
    monkeypatch.setitem(sys.modules, "stanza", sys.modules.get("stanza"))
    for semilla in range(6):
        r = random.Random(500 + semilla)
        n = r.randint(3, 6)
        chs, ini = [], 0
        for i in range(n):
            a = r.choice(NOMBRES[:3])
            x = f"{a} atacó Villa{chr(65 + i) * 4} Alta."
            chs.append(fragmento(x, seq=i, inicio=ini))
            ini += len(x) + 1
        conj = tmp_path / f"c{semilla}"
        conj.mkdir()
        (conj / "fragmentos.jsonl").write_text("\n".join(c.model_dump_json() for c in chs))
        (conj / "analisis.json").write_text(json.dumps(
            {chs[0].document_id: MotorIntegrado(analizador=AnalizadorFalso({})).analizar(chs)}))
        roto = {"chunk": r.randrange(n), "activo": False}

        def pedir(self, cuerpo):
            p = cuerpo["messages"][-1]["content"]
            if cuerpo.get("format"):
                ident = "distinta" in str(cuerpo["format"])
                txt = json.dumps({e["id"]: "misma" if ident else "sustenta" for e in json.loads(p)["elementos"]})
                if roto["activo"] and not ident and chs[roto["chunk"]].text in p:
                    txt = "{roto"
            else:
                c = next(c for c in chs if c.text in p)
                w = c.text[:-1].split(" atacó ")
                txt = respuesta_le([P(w[0]), L(w[1]), ("afirmacion", "atacó", {"s": w[0], "o": w[1], "f": F})])
            return {"message": {"content": txt}, "done_reason": "stop", "eval_count": 10, "prompt_eval_count": 100,
                    "eval_duration": 1e9, "prompt_eval_duration": 0, "load_duration": 0}
        monkeypatch.setattr(CV.Ollama, "_pedir", pedir)

        def lanzar(sal):
            rc = CV.main(["--conjunto", str(conj), "--salida", str(sal), "--max-segundos", "9000",
                          "--max-tokens", "9999999", "--carga-unica"])
            lote = json.loads(next(sal.rglob("lote.json")).read_text())
            return rc, lote

        def publicado(lote):
            return (sorted(c["predicate"]["label_es"] + str(c["decision"]["auto_accepted"]) for c in lote["claims"]),
                    sorted(e["preferred_label"] + str(e["decision"]["auto_accepted"]) for e in lote["entities"]),
                    sorted(lote["chunk_ids_processed"]))
        roto["activo"] = False
        rc0, sano = lanzar(tmp_path / f"sano{semilla}")
        assert rc0 == 0 and len(sano["chunk_ids_processed"]) == n
        roto["activo"] = True
        sal = tmp_path / f"roto{semilla}"
        rc1, lote1 = lanzar(sal)
        assert lote1["chunk_ids_pending"] == [chs[roto["chunk"]].chunk_id], semilla
        assert len(lote1["chunk_ids_processed"]) == n - 1, semilla
        roto["activo"] = False
        rc2, lote2 = lanzar(sal)                                  # relanzar, misma salida, respuesta buena
        assert rc2 == 0 and publicado(lote2) == publicado(sano), semilla


# ------------------------------------------------------------------ T2 (transitividad)
def test_t2_misma_por_transitividad_sin_preguntar_y_distinta_de_por_medio_es_conflicto():
    from s9k_engine.engine import _Ejecucion
    from s9k_contrato.comun import ValueKind  # noqa: F401  (importa el contrato)
    e = _Ejecucion.__new__(_Ejecucion)
    e.diag, e.menciones = {}, {}
    e.memo_par = {(("c", 0, 1), ("c", 5, 6)): "misma", (("c", 5, 6), ("c", 9, 10)): "misma"}
    f = e.misma_transitiva()
    assert f(("c", 0, 1), ("c", 9, 10)) == "misma"
    # El diagnóstico dice qué par se dedujo y desde qué pares.
    assert e.diag["pares_deducidos"] == [{"par": ["«?» c:0-1", "«?» c:9-10"],
                                          "desde": [["«?» c:0-1", "«?» c:5-6"], ["«?» c:5-6", "«?» c:9-10"]]}]
    e.memo_par[(("c", 0, 1), ("c", 9, 10))] = "distinta"
    f = e.misma_transitiva()
    assert f(("c", 0, 1), ("c", 9, 10)) is None and f(("c", 0, 1), ("c", 5, 6)) is None


# ------------------------------------------------------------------ T3 y tokens
def test_t3_y_tope_de_tokens_en_la_extraccion_deja_pendientes_no_fallidos(tmp_path, monkeypatch):
    from medicion import comparar_variantes as CV
    from s9k_engine.engine import MotorIntegrado
    chs, ini = [], 0
    for i in range(6):
        x = f"Aldo{chr(97 + i) * 3} Ferro atacó Villa{chr(65 + i) * 4} Alta."
        chs.append(fragmento(x, seq=i, inicio=ini))
        ini += len(x) + 1
    conj = tmp_path / "c"
    conj.mkdir()
    (conj / "fragmentos.jsonl").write_text("\n".join(c.model_dump_json() for c in chs))
    (conj / "analisis.json").write_text(json.dumps({chs[0].document_id: MotorIntegrado(analizador=AnalizadorFalso({}))
                                                    .analizar(chs)}))

    def pedir(self, cuerpo):
        p = cuerpo["messages"][-1]["content"]
        if cuerpo.get("format"):
            txt = json.dumps({e["id"]: "sustenta" for e in json.loads(p)["elementos"]})
        else:
            c = next(c for c in chs if c.text in p)
            w = c.text[:-1].split(" atacó ")
            txt = respuesta_le([P(w[0]), L(w[1]), ("afirmacion", "atacó", {"s": w[0], "o": w[1], "f": F})])
        return {"message": {"content": txt}, "done_reason": "stop", "eval_count": 100, "prompt_eval_count": 1000,
                "eval_duration": 1e9, "prompt_eval_duration": 0, "load_duration": 0}
    monkeypatch.setattr(CV.Ollama, "_pedir", pedir)
    monkeypatch.setattr(CV.CargaUnica, "comprobar", lambda s: None)
    monkeypatch.setenv("S9K_OLLAMA_URL", "http://ollama.invalid")
    monkeypatch.delenv("S9K_IA_GUARDA_CMD", raising=False)
    monkeypatch.setitem(sys.modules, "stanza", sys.modules.get("stanza"))
    rc = CV.main(["--conjunto", str(conj), "--salida", str(tmp_path / "s"), "--max-segundos", "9000",
                  "--max-tokens", "3000", "--carga-unica"])
    r = json.loads((tmp_path / "s" / "resumen.json").read_text())
    f = r["documentos"][0]["ER"]
    assert rc == CV.SALIDA_PRESUPUESTO_AGOTADO and f["agotado"] and f["fallidos"] == 0
    assert f["pendientes"] >= 1 and f["procesados"] + f["pendientes"] == 6
    # Cuarta revisión: con tope de tokens, la extracción deja la reserva de verificación en tokens: lo extraído se
    # verifica entero (cada llamada simulada son 1.100 tokens; reserva por fragmento, 4.000).
    rc = CV.main(["--conjunto", str(conj), "--salida", str(tmp_path / "s2"), "--max-segundos", "9000",
                  "--max-tokens", "12000", "--carga-unica"])
    r = json.loads((tmp_path / "s2" / "resumen.json").read_text())
    f = r["documentos"][0]["ER"]
    assert rc == CV.SALIDA_PRESUPUESTO_AGOTADO and r["presupuesto"]["usados_tokens"] <= 12000
    assert f["procesados"] >= 1 and f["aceptadas"] == f["procesados"] and f["fallidos"] == 0


# ------------------------------------------------------------------ ámbito
def test_sin_ambito_en_el_lote_la_candidata_tambien_necesita_nivel():
    from s9k_contrato.comun import Etiqueta, NivelVisibilidad
    from s9k_contrato.conocimiento import Evidence
    from s9k_contrato.ids import ambito_raiz, derive_id, sha256_de
    from s9k_contrato.motor import EntityCandidate
    from fabricas import VAULT, DOC
    from s9k_engine.engine import MotorIntegrado
    raiz = ambito_raiz(VAULT)
    t, q = "Aldo Ferro atacó Torre Alta.", "Aldo Ferro vivía en Isla Rota."
    for amb_c, nivel, usada in ((None, None, False), (raiz, None, False),
                                (raiz, NivelVisibilidad.pendiente_clasificacion, False),
                                (raiz, NivelVisibilidad.general, True), (None, NivelVisibilidad.general, True)):
        cand = EntityCandidate(entity_id=derive_id("ent", VAULT, "otra"), preferred_label=A,
                               entity_type=Etiqueta(code="persona", label_es="persona"), ambito_id=amb_c,
                               nivel_visibilidad=nivel,
                               evidences=[Evidence(evidence_id=derive_id("evd", VAULT, "x"), document_id=DOC,
                                                   source_hash=sha256_de(b"z"), chunk_id=derive_id("chk", VAULT, "z"),
                                                   quote=q, char_start=0, char_end=len(q), anchor_verified=True)])
        v = VerificadorFalso(identidad=lambda e: "misma")
        ctx = contexto(GeneradorFalso([P(A), L("Torre Alta")], [("afirmacion", "atacó", {"s": A, "o": "Torre Alta",
                                                                                        "f": F})]),
                       v, BusquedaFalsa([cand]))
        lote = MotorIntegrado(analizador=AnalizadorFalso({})).process([fragmento(t)], ctx)
        assert any(q in p.prompt for p in v.peticiones) is usada, (amb_c, nivel)
        assert any(i.code == "candidata_fuera_de_alcance" for i in lote.issues) is not usada, (amb_c, nivel)


# ------------------------------------------------------------------ cifras y fechas
def test_cifras_recobradas_sin_que_entre_ninguna_erronea():
    from s9k_engine import claims as cl

    class X:
        def __init__(self, v, u):
            self.attributes = {"valor": v, "unidad": u, "tipo_valor": "cantidad"}
    adj = {"grandes": "ADJ", "viejas": "ADJ", "de": "ADP"}.get
    casos = [("Aldo Ferro mandó 12 naves.", "12", "naves", 12.0), ("Aldo Ferro mandó las 12 naves.", "las 12 naves",
                                                                   "naves", 12.0),
             ("Aldo Ferro mandó 12 grandes naves.", "12 grandes naves", "naves", 12.0),
             ("Aldo Ferro mandó 12 grandes naves.", "12", "naves", 12.0),
             # Lo que N2 cerró sigue cerrado: otro número, unidad que no sigue, hora, número repetido, sustantivo
             ("Aldo Ferro mandó 12 naves y 40 jinetes.", "40", "naves", None),
             ("Aldo Ferro llegó a las 12 con naves.", "las 12", "naves", None),
             ("Aldo Ferro mandó 12 naves y 12 jinetes.", "12", "naves", None),
             ("Aldo Ferro mandó 12 de las naves.", "12", "naves", None),
             ("Aldo Ferro mandó 12.000 naves.", "12", "naves", None),
             ("Aldo Ferro mandó 2 mil naves.", "2 mil naves", "naves", None)]
    for cita, v, u, num in casos:
        val, _ = cl.valor(X(v, u), cita, None, adj)
        assert val.number == num, (cita, v)
        assert (val.unit == u) is (num is not None), (cita, v)


def test_fechas_con_acotacion_e_intervalo_con_guion_conservan_la_fecha():
    from s9k_engine import claims as cl
    from s9k_contrato.comun import TemporalPrecision as T

    class X:
        def __init__(self, o, ini, fin=None, prec="anio"):
            self.attributes = {"tiempo_texto": o, "tiempo_inicio": ini, "tiempo_fin": fin, "tiempo_precision": prec,
                               "tiempo_calendario": "gregoriano"}
    for o, ini, fin, prec, esperado in (("hacia 1204", "1204", None, "exacta", (T.aproximada, "1204", None)),
                                        ("verano de 1204", "1204", None, "anio", (T.aproximada, "1204", None)),
                                        ("1120-1175", "1120", "1175", "intervalo", (T.intervalo, "1120", "1175")),
                                        ("1120–1175", "1120", "1175", "intervalo", (T.intervalo, "1120", "1175")),
                                        ("antes de 1204", "1204", None, "anio", (T.desconocida, None, None)),
                                        ("1175-1120", "1120", "1175", "intervalo", (T.desconocida, None, None)),
                                        ("hacia 1204", "1205", None, "anio", (T.desconocida, None, None))):
        t, _ = cl.tiempo(X(o, ini, fin, prec), f"Aldo Ferro gobernó {o}.")
        assert (t.precision, t.start, t.end) == esperado, o
        assert t.original_text == o


# ------------------------------------------------------------------ denominaciones
def test_denominacion_sin_forma_de_alias_no_publica_un_hecho_autoaceptado():
    for pred, upos in (("recibió el sobrenombre de", {"recibió": "VERB"}), ("conocido por", {"conocido": "VERB"}),
                       ("a quien llamaban", {"llamaban": "VERB"})):
        t = f"Aldo Ferro, {pred} Zurdo Negro, gobernó Torre Alta."
        ch = fragmento(t)
        lote = ejecutar([ch], GeneradorFalso([P(A), L("Torre Alta")],
                                             [("afirmacion", pred, {"s": A, "p": pred, "o": "Zurdo Negro", "f": F})]),
                        VerificadorFalso(identidad=lambda e: "misma"),
                        documentos={ch.chunk_id: documento_stanza(t, verbos=("gobernó",), upos=upos)})
        assert lote.claims and not any(c.decision.auto_accepted for c in lote.claims), pred


# ------------------------------------------------------------------ M6 (regla definitiva)
def test_m6_rota_cortada_o_sin_filas_cada_una_con_su_regla():
    """Fila rota en respuesta terminada: se publican las buenas, sin reintento. Cortada (length o sin cerrar): UN
    reintento con más salida; si sigue cortada, procesado con `respuesta_cortada` y lo recuperado, verificado igual.
    Sin filas: un reintento real y fallido. `completo_sin_hechos` solo con respuesta íntegra y vacía."""
    from s9k_contrato.proveedores import FinishReason
    t = "Aldo Ferro sirvió a Bruno Sala."
    R = respuesta_le([P(A), P("Bruno Sala"), ("afirmacion", "sirvió a", {"s": A, "o": "Bruno Sala", "f": F})])
    rota = R.replace('"entidad": "Bruno Sala"', '"entidad": "Bruno "Sala"')

    def lanzar(respuestas):
        """`respuestas`: lista de (texto, fin) por intento; la última se repite."""
        ch, pedidas = fragmento(t), []

        def gen(q):
            pedidas.append(q)
            x, f = respuestas[min(len(pedidas), len(respuestas)) - 1]
            return resultado(x, f)
        lote = ejecutar([ch], GeneradorFalso(gen), VerificadorFalso(identidad=lambda e: "misma"))
        sin_violaciones(lote, ch)
        return ch, lote, pedidas, {i.code: i for i in lote.issues}

    # Fila rota, lista cerrada: procesado, publica lo bueno, un solo intento.
    ch, lote, pedidas, inc = lanzar([(rota, FinishReason.stop)])
    assert lote.chunk_ids_processed == [ch.chunk_id] and len(pedidas) == 1 and "filas_perdidas" in inc
    assert [c.predicate.label_es for c in lote.claims] == ["sirvió a"]
    assert any(c.decision.auto_accepted for c in lote.claims)        # pasó la misma verificación
    # Cortada (sin cerrar con fin=stop, o fin=length): un reintento con más salida; sigue cortada → procesado.
    for texto, fin in ((R[:-60], FinishReason.stop), (R[:-60], FinishReason.length), (R, FinishReason.length)):
        ch, lote, pedidas, inc = lanzar([(texto, fin)])
        assert len(pedidas) == 2 and pedidas[1].max_tokens > pedidas[0].max_tokens, (texto[-20:], fin)
        assert lote.chunk_ids_processed == [ch.chunk_id] and "respuesta_cortada" in inc, (texto[-20:], fin)
        assert "recuperada" in inc["respuesta_cortada"].message_es and "faltar" in inc["respuesta_cortada"].message_es
        assert lote.outcome.value != "completo_sin_hechos" or not lote.claims
    # El reintento llega entero: sin incidencia, publica todo.
    ch, lote, pedidas, inc = lanzar([(R[:-60], FinishReason.length), (R, FinishReason.stop)])
    assert len(pedidas) == 2 and "respuesta_cortada" not in inc and lote.outcome.value == "completo"
    # Sin ninguna fila: un reintento real (dos peticiones, no más) y fallido.
    for fin in (FinishReason.stop, FinishReason.length):
        ch, lote, pedidas, inc = lanzar([(R[:25], fin)])
        assert len(pedidas) == 2 and lote.chunk_ids_failed == [ch.chunk_id], fin
        assert {"respuesta_truncada", "json_invalido"} & set(inc), fin
    # Íntegra y vacía: completo_sin_hechos.
    ch, lote, pedidas, inc = lanzar([(respuesta_le([]), FinishReason.stop)])
    assert lote.outcome.value == "completo_sin_hechos" and len(pedidas) == 1


def test_m6_documento_con_fragmentos_cortados_no_es_par_completo_en_la_medicion(tmp_path, monkeypatch):
    """Ejecutor real con Ollama simulado: un fragmento cuya extracción llega cortada también en el reintento se
    procesa con lo recuperado, pero el documento no cuenta como par completo y el corte se cuenta aparte."""
    from medicion import comparar_variantes as CV
    from s9k_engine.engine import MotorIntegrado
    chs, ini = [], 0
    for i in range(3):
        x = f"Aldo{chr(97 + i) * 3} Ferro atacó Villa{chr(65 + i) * 4} Alta."
        chs.append(fragmento(x, seq=i, inicio=ini))
        ini += len(x) + 1
    conj = tmp_path / "c"
    conj.mkdir()
    (conj / "fragmentos.jsonl").write_text("\n".join(c.model_dump_json() for c in chs))
    (conj / "analisis.json").write_text(json.dumps({chs[0].document_id: MotorIntegrado(analizador=AnalizadorFalso({}))
                                                    .analizar(chs)}))
    corta, llamadas = {"activo": False}, []

    def pedir(self, cuerpo):
        llamadas.append(cuerpo)
        p = cuerpo["messages"][-1]["content"]
        if cuerpo.get("format"):
            txt = json.dumps({e["id"]: "misma" if "distinta" in str(cuerpo["format"]) else "sustenta"
                              for e in json.loads(p)["elementos"]})
        else:
            c = next(c for c in chs if c.text in p)
            w = c.text[:-1].split(" atacó ")
            txt = respuesta_le([P(w[0]), L(w[1]), ("afirmacion", "atacó", {"s": w[0], "o": w[1], "f": F})])
            if corta["activo"] and c is chs[1]:
                txt = txt[:-30]                                    # sin cerrar, también en el reintento
        return {"message": {"content": txt}, "done_reason": "stop", "eval_count": 10, "prompt_eval_count": 100,
                "eval_duration": 1e9, "prompt_eval_duration": 0, "load_duration": 0}
    monkeypatch.setattr(CV.Ollama, "_pedir", pedir)
    monkeypatch.setattr(CV.CargaUnica, "comprobar", lambda s: None)
    monkeypatch.setenv("S9K_OLLAMA_URL", "http://ollama.invalid")
    monkeypatch.delenv("S9K_IA_GUARDA_CMD", raising=False)
    monkeypatch.setitem(sys.modules, "stanza", sys.modules.get("stanza"))

    def lanzar(nombre):
        sal = tmp_path / nombre
        rc = CV.main(["--conjunto", str(conj), "--salida", str(sal), "--max-segundos", "9000", "--max-tokens",
                      "9999999", "--carga-unica"])
        return rc, json.loads((sal / "resumen.json").read_text())
    rc, r = lanzar("sano")
    assert rc == 0 and r["pares_completos"] == 1 and r["fragmentos_cortados"]["ER"] == 0
    corta["activo"] = True
    rc, r = lanzar("cortado")
    f = r["documentos"][0]["ER"]
    assert f["procesados"] == 3 and f["cortados"] == 1
    assert r["pares_completos"] == 0 and r["fragmentos_cortados"]["ER"] == 1
    assert rc == CV.SALIDA_DOCUMENTOS_INCOMPLETOS                 # V2: código de salida propio
    # V3: relanzar con todo grabado (la cortada y su reintento incluidos) no hace ninguna llamada y da lo mismo.
    llamadas.clear()
    rc2, r2 = lanzar("cortado")
    assert llamadas == [] and rc2 == rc
    assert r2["documentos"][0]["ER"]["cortados"] == 1 and r2["pares_completos"] == 0


# ------------------------------------------------------------------ cuarta revisión
def _ejecutor(tmp_path, monkeypatch, n=12, ext=500, ver=60, roto=(), corta_una=(), salida=None, llamadas=None):
    """Ejecutor real con Ollama simulado: `roto` = fragmentos con el soporte roto siempre; `corta_una` = fragmentos
    cuya extracción llega cortada solo en el primer intento (el reintento con más salida la arregla)."""
    from medicion import comparar_variantes as CV
    from s9k_engine.engine import MotorIntegrado
    chs, ini = [], 0
    for i in range(n):
        x = f"Aldo{chr(97 + i % 26) * 3} Ferro atacó Villa{chr(65 + i % 26) * 4} Alta."
        chs.append(fragmento(x, seq=i, inicio=ini))
        ini += len(x) + 1
    conj = salida.parent / f"{salida.name}-c" if salida else tmp_path / f"c{len(list(tmp_path.iterdir()))}"
    conj.mkdir(exist_ok=True)
    (conj / "fragmentos.jsonl").write_text("\n".join(c.model_dump_json() for c in chs))
    (conj / "analisis.json").write_text(json.dumps({chs[0].document_id: MotorIntegrado(analizador=AnalizadorFalso({}))
                                                    .analizar(chs)}))

    def pedir(self, cuerpo):
        if llamadas is not None:
            llamadas.append(cuerpo)
        p = cuerpo["messages"][-1]["content"]
        fin = "stop"
        if cuerpo.get("format"):
            ident = "distinta" in str(cuerpo["format"])
            txt = json.dumps({e["id"]: "misma" if ident else "sustenta" for e in json.loads(p)["elementos"]})
            if not ident and any(chs[k].text in p for k in roto):
                txt = "{roto"
            s = ver
        else:
            i = next(i for i, c in enumerate(chs) if c.text in p)
            w = chs[i].text[:-1].split(" atacó ")
            txt = respuesta_le([P(w[0]), L(w[1]), ("afirmacion", "atacó", {"s": w[0], "o": w[1], "f": F})])
            largo = cuerpo["options"]["num_predict"] > 3072
            s = 2 * ext if largo else ext
            if i in corta_una and not largo:
                txt, fin = txt[:-60], "length"
        return {"message": {"content": txt}, "done_reason": fin, "eval_count": 100, "prompt_eval_count": 1000,
                "eval_duration": s * 1e9, "prompt_eval_duration": 0, "load_duration": 0}
    monkeypatch.setattr(CV.Ollama, "_pedir", pedir)
    monkeypatch.setattr(CV.CargaUnica, "comprobar", lambda s: None)
    monkeypatch.setenv("S9K_OLLAMA_URL", "http://ollama.invalid")
    monkeypatch.delenv("S9K_IA_GUARDA_CMD", raising=False)
    monkeypatch.setitem(sys.modules, "stanza", sys.modules.get("stanza"))
    sal = salida or tmp_path / f"s{len(list(tmp_path.iterdir()))}"
    rc = CV.main(["--conjunto", str(conj), "--salida", str(sal), "--max-segundos", "5400", "--max-tokens", "9999999",
                  "--carga-unica"])
    return CV, rc, json.loads((sal / "resumen.json").read_text())


def test_v1_un_fragmento_cortado_no_cuesta_la_medicion_de_los_demas(tmp_path, monkeypatch):
    _, _, sano = _ejecutor(tmp_path, monkeypatch)
    _, _, cortado = _ejecutor(tmp_path, monkeypatch, corta_una=(0,))
    p0, p1 = sano["documentos"][0]["ER"]["procesados"], cortado["documentos"][0]["ER"]["procesados"]
    # El reintento (el doble de salida) cuesta como dos extracciones; no más fragmentos que eso.
    assert p1 >= p0 - 2, (p0, p1)
    assert cortado["presupuesto"]["usados_s"] <= 5400
    assert cortado["documentos"][0]["ER"]["aceptadas"] == p1     # lo extraído se verificó entero


def test_v2_pendientes_o_fallidos_sin_agotar_no_son_par_completo(tmp_path, monkeypatch):
    CV, rc, r = _ejecutor(tmp_path, monkeypatch, n=3, ext=60, ver=20, roto=(1,))
    f = r["documentos"][0]["ER"]
    assert not r["presupuesto"]["agotado"] and f["pendientes"] == 1
    assert r["pares_completos"] == 0 and rc == CV.SALIDA_DOCUMENTOS_INCOMPLETOS
    CV, rc, r = _ejecutor(tmp_path, monkeypatch, n=3, ext=60, ver=20)
    assert r["pares_completos"] == 1 and rc == 0


def test_v4_cifras_dudosas_por_lo_anterior_quedan_como_texto():
    from types import SimpleNamespace as S
    from s9k_engine import claims as cl

    def v(cita, val, u, adj=()):
        r, _ = cl.valor(S(attributes={"valor": val, "unidad": u, "tipo_valor": "cantidad"}), cita, None,
                        lambda w: "ADJ" if w in adj else "NOUN")
        return r.number
    for cita, val, u, adj in (("mandó entre 10 y 12 naves.", "12", "naves", ()),
                              ("mandó de 10 a 12 naves.", "12", "naves", ()),
                              ("mandó 10 o 12 naves.", "12", "naves", ()),
                              ("mandó entre 10 y 12 naves.", "12 naves", "naves", ()),
                              ("mandó 1 200 naves.", "200", "naves", ()),
                              ("recorrió 12 medias leguas.", "12 medias leguas", "leguas", ("medias",)),
                              ("mandó casi 12 naves.", "12", "naves", ()),
                              ("llegó a las 12 horas.", "las 12 horas", "horas", ())):
        assert v(cita, val, u, adj) is None, cita
    for cita, val, u, adj in (("mandó más de 12 naves.", "12", "naves", ()), ("mandó 12 naves.", "12", "naves", ()),
                              ("mandó las 12 naves.", "las 12 naves", "naves", ()),
                              ("mandó 12 grandes naves.", "12 grandes naves", "naves", ("grandes",))):
        assert v(cita, val, u, adj) == 12.0, cita


def test_denominacion_no_se_traga_otros_usos_de_llamar_o_conocer():
    for pred in ("llamó a", "fue llamado por", "era conocido de"):
        t = f"Aldo Ferro {pred} Bruno Sala."
        ch = fragmento(t)
        lote = ejecutar([ch], GeneradorFalso([P(A), P("Bruno Sala")],
                                             [("afirmacion", pred, {"s": A, "o": "Bruno Sala", "f": F})]),
                        VerificadorFalso(identidad=lambda e: "misma"))
        sin_violaciones(lote, ch)
        assert any(c.decision.auto_accepted for c in lote.claims), pred
