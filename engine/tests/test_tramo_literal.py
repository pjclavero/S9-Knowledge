"""B02.4 (orden del propietario, 23-12): pérdidas de evidencia por paráfrasis.

Si la cita de un hecho no aparece ni literal ni tolerantemente, el código busca el tramo LITERAL
del fragmento con las mismas palabras salvo la flexión y los signos que no cierran frase. La
evidencia es ese tramo, la cita del modelo queda en el diagnóstico, el hecho se verifica contra
el texto literal (nunca por regla) y nunca se acepta automáticamente. Si cambia un número, un
nombre propio, una palabra corta o el número de palabras, o hay más de un tramo posible, no se
ancla y queda como incidencia visible. Nombres inventados.
"""
from __future__ import annotations

from types import SimpleNamespace

from s9k_engine.anchoring import EstadoAnclaje, tramos_por_flexion
from s9k_engine.claims import anclar_hecho
from test_anclaje_tolerante import _lote, sin_violaciones
from test_ronda4 import ARBOL, F, _regla

TEXTO = ("Cuando cayó la casa, su tía le confió a un herrero de la Liga Austral y allí sirvió 3 años "
         "con el sello 12345.")
CITA = "confiado a un herrero de la Liga Austral"


def _hecho(cita):
    return SimpleNamespace(extraction_text=cita, extraction_class="afirmacion", attributes={})


def test_la_parafrasis_por_flexion_se_ancla_al_tramo_literal_y_solo_a_el():
    [(a, b)] = tramos_por_flexion(TEXTO, CITA)
    assert TEXTO[a:b] == "confió a un herrero de la Liga Austral"
    estado, cita, ext = anclar_hecho(TEXTO, _hecho(CITA), [(0, len(TEXTO))], None)
    assert estado == EstadoAnclaje.por_tramo_literal and ext == (a, b) and cita == (0, len(TEXTO))
    # Signos que no cierran frase: «casa su tía» / «casa, su tía».
    assert [TEXTO[x:y] for x, y in tramos_por_flexion(TEXTO, "cayó la casa su tía le confió")] == \
        ["cayó la casa, su tía le confió"]


def test_numero_nombre_palabra_corta_negacion_o_frase_distinta_no_se_anclan():
    for cita in ("confiado a un herrero de la Liga Australa",     # nombre propio flexionado
                 "confiado a un herrero de la Liga Boreal",       # otro nombre propio
                 "confiado a una herrero de la Liga Austral",     # palabra corta distinta
                 "no confiado a un herrero de la Liga Austral",   # negación añadida (otra palabra)
                 "confiado a herrero de la Liga Austral",         # falta una palabra
                 "allí sirvió 4 años",                            # número distinto
                 "con el sello 12346",                            # número distinto con la misma «raíz»
                 "allí sirviendo 3 años",                         # flexión demasiado larga
                 "confiaba a un herrero sabio de la Liga",        # palabra inexistente
                 "confiado a"):                                   # demasiado corta
        assert tramos_por_flexion(TEXTO, cita) == [], cita
    assert tramos_por_flexion("Le confió la llave. Cayó la casa.", "confiado la llave cayó la casa") == []


def test_varios_tramos_posibles_no_se_anclan():
    texto = "Su tía le confió a un herrero la llave; su tío le confiaba a un herrero el sello."
    assert len(tramos_por_flexion(texto, "confiado a un herrero")) == 2
    assert anclar_hecho(texto, _hecho("confiado a un herrero"), [(0, len(texto))], None) == \
        (EstadoAnclaje.ambiguo, None, None)


def test_hecho_anclado_por_parafrasis_se_verifica_contra_el_literal_y_nunca_se_autoacepta():
    texto = "Tomás Ruiz engañó siempre a Irene Valdés."
    ch, lote, _ = _lote(texto, "engañó siempre a Irene Valdés")          # control: cita literal
    assert [c.decision.auto_accepted for c in lote.claims] == [True]
    ch, lote, _ = _lote(texto, "engañaba siempre a Irene Valdés")        # paráfrasis por flexión
    sin_violaciones(lote, ch)
    [c] = lote.claims
    evs = {x.evidence_id: x.quote for x in lote.evidences}
    assert evs[c.evidence_ids[0]] == texto                               # evidencia = texto literal
    assert c.decision.status.value == "sustentado" and c.decision.auto_accepted is False


def test_hecho_sin_tramo_literal_queda_como_incidencia_visible():
    ch, lote, _ = _lote("Tomás Ruiz engañó siempre a Irene Valdés.", "traicionó a Irene Valdés")
    sin_violaciones(lote, ch)
    assert not lote.claims
    [i] = [x for x in lote.issues if x.code == "hecho_sin_cita_localizada"]
    assert i.code == "hecho_sin_cita_localizada" and "traicionó a Irene Valdés" in i.message_es
    assert i.chunk_id == ch.chunk_id


def test_hecho_anclado_por_parafrasis_nunca_se_verifica_por_regla():
    # Con la cita literal, la regla sintáctica lo sostiene sin el verificador (test_ronda4); con la
    # paráfrasis, el mismo hecho va al verificador generativo con la frase literal.
    r = [("afirmacion", "Irene Valdés fundaba Montefrío", {"s": "Irene Valdés", "p": "fundó", "o": "Montefrío", **F})]
    c, enviadas = _regla("Irene Valdés fundó Montefrío.", ARBOL, r=r)
    assert len(enviadas) == 1                                       # al verificador, no por regla
    assert c.decision.auto_accepted is False
