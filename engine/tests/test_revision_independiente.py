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
